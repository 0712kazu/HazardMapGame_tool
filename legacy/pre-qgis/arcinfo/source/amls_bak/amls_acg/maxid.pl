$city=$ARGV[0];
$max=0;
open(IN,"tmp.dat") || die "Can't open tmp.dat\n";
while(<IN>){
	s/\s+$//;
	$id=$_+0;
	if($id > $max){
		$max=$id;
	}
}
print "$city,$max\n";
