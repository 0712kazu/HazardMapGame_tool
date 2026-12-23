open(IN,"tmp.dat") || die "Can't open tmp.dat\n";
open(OUT,">tmp.csv") || die "Can't open tmp.csv\n";
while(<IN>){
	s/\s+$//;
	@fld=split(/,/,$_);
	$sum=$sum+$fld[1];
	$id_list{$fld[0]}=1;
	if($idj{$fld[1]} eq ''){
		$idj{$fld[1]}=$fld[0];
	}
	else{
		$idj{$fld[1]}=sprintf("%s,%s",$idj{$fld[1]},$fld[0]);
	}
}
foreach $ave (sort{$a<=>$b}(keys(%idj))){
	@ids=split(/,/,$idj{$ave});
	$len=@ids;
	for($i=0;$i<$len;$i++){
		$total_ave=$total_ave+$ave;
	}
	for($i=0;$i<$len;$i++){
		$id=$ids[$i];
		$per=$total_ave/$sum;
		$lank{$id}=1;
		if($per > 0.5){
			$lank{$id}=2;
		}
		if($per > 0.8){
			$lank{$id}=3;
		}
#		print "$id,$ave,$total_ave,$per,$lank{$id}\n";
	}
}
foreach $id (sort{$a<=>$b}(keys(%id_list))){
	print OUT "$id,$lank{$id}\n";
}